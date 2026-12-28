-- 随应AI SavaWork 增量 SQL 009：对话分享表 conversation_shares
-- 用途：分享链接（internal 企业内部须登录 / public 公开链接无需登录）
--       的创建、列表、撤销、查看判权与审计追溯；导出不建表，
--       只记 audit_logs 审计。
-- 幂等：CREATE TABLE IF NOT EXISTS，重复执行不报错、不改已有数据；
--       若表已存在但结构不同，本脚本不会自动补列，执行后须按下文
--       核对查询确认列齐全再重启服务。
-- 执行前：先备份数据库（见 docs/serve/run-share-export.md），
--         确认当前库为 savawork 且 001-008 已执行。
-- 口径：ID 字符串不透明、时间 UTC 存储 datetime(3)、逻辑删除、
--       来源端标记；分享令牌明文不落库，只存 sha256 哈希。

CREATE TABLE IF NOT EXISTS conversation_shares (
    -- 主键，不透明字符串 ID，shr_ 加随机串
    id VARCHAR(36) NOT NULL COMMENT '主键，不透明字符串ID，shr_加随机串',
    -- 被分享会话 ID，关联 conversations.id（不建外键，与全站口径一致）
    conversation_id VARCHAR(36) NOT NULL COMMENT '被分享会话ID，关联conversations.id',
    -- 分享创建者 ID，列表与撤销判权依据
    owner_user_id VARCHAR(36) NOT NULL COMMENT '分享创建者ID，关联users.id，列表与撤销判权依据',
    -- 可见范围 internal/public
    visibility VARCHAR(16) NOT NULL COMMENT '可见范围：internal企业内部须登录/public公开链接无需登录',
    -- 令牌 sha256 哈希唯一，查看时按哈希定位，明文不落库
    token_hash VARCHAR(64) NOT NULL COMMENT '分享令牌sha256哈希，64位十六进制，明文不落库',
    -- 创建时刻会话标题快照
    title_snapshot VARCHAR(500) NULL COMMENT '分享时刻会话标题快照，会话改名不影响分享页标题',
    -- 对话快照 JSON 全量冻结
    snapshot JSON NULL COMMENT '对话快照JSON：title与messages数组含角色正文时间出处标题链接页码片段',
    -- 快照消息条数冗余，免解析 JSON
    message_count INT NOT NULL DEFAULT 0 COMMENT '快照消息条数，列表与审计快速展示',
    -- 累计查看次数
    view_count BIGINT NOT NULL DEFAULT 0 COMMENT '累计成功查看次数',
    -- 最近查看时间
    last_viewed_at DATETIME(3) NULL COMMENT '最近一次成功查看时间UTC，从未查看为NULL',
    -- 过期时间，NULL 长期有效
    expires_at DATETIME(3) NULL COMMENT '过期时间UTC，NULL长期有效，到期查看统一404',
    -- 撤销时间，NULL 未撤销
    revoked_at DATETIME(3) NULL COMMENT '撤销时间UTC，NULL未撤销，非空链接立即失效',
    -- 创建时间 UTC
    created_at DATETIME(3) NOT NULL COMMENT '创建时间UTC',
    -- 更新时间 UTC
    updated_at DATETIME(3) NOT NULL COMMENT '更新时间UTC',
    -- 逻辑删除时间，撤销时填写
    deleted_at DATETIME(3) NULL COMMENT '逻辑删除时间UTC，撤销时填写，行保留供列表与审计',
    -- 创建来源端
    created_platform VARCHAR(16) NOT NULL DEFAULT 'desktop' COMMENT '创建来源端：desktop/web/mobile',
    -- 最后更新来源端
    updated_platform VARCHAR(16) NULL COMMENT '最后更新来源端：desktop/web/mobile',
    -- 主键约束
    PRIMARY KEY (id),
    -- 令牌哈希唯一，查看定位与防重复
    UNIQUE KEY uk_conversation_shares_token_hash (token_hash),
    -- 按会话列分享（列表接口）
    KEY idx_conversation_shares_conversation (conversation_id, created_at),
    -- 按创建者查分享（管理统计预留）
    KEY idx_conversation_shares_owner (owner_user_id, created_at),
    -- 按过期时间巡检（后续清理预留）
    KEY idx_conversation_shares_expires (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='会话分享表：创建时刻对话快照、可见范围两档、令牌只存sha256哈希、可过期可撤销';

-- 执行后核对（手动运行，应返回 17 行列定义且注释非空）：
-- SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_COMMENT
-- FROM information_schema.COLUMNS
-- WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'conversation_shares'
-- ORDER BY ORDINAL_POSITION;
-- 核对索引（应含主键、token_hash 唯一键与三个普通索引）：
-- SHOW INDEX FROM conversation_shares;
